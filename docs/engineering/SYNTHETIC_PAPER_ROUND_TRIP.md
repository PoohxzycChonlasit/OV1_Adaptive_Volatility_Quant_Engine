# Synthetic Paper Round Trip

This demonstration exercises one deterministic, fixture-only BTC long-call
intent, paper guard, synthetic buy and close, SQLite journal replay, and the
persisted Emergency Stop gate. It is an engineering acceptance fixture, not a
strategy, market replay, simulated venue, or trading result.

## Run

Choose a new absolute SQLite path outside the repository. The parent directory
must already exist; the command refuses to overwrite an existing database.

```powershell
$paperDatabase = Join-Path $env:TEMP ("ov1-paper-fixture-" + [guid]::NewGuid().ToString("N") + ".sqlite3")
ov1 paper-fixture-demo --database $paperDatabase
```

The command bypasses environment and `.env` loading. It constructs empty
credentials, keeps live authority disabled, uses an explicitly synthetic
runtime source, never starts a runtime worker, and has no exchange order
adapter. The synthetic runtime source is rejected by `start()`.

The fixed fixture uses 1 call contract, a USDC 100 strike, a USDC 5 premium, a
USDC 115 terminal underlying value, and USDC 0.10 fee on each side. The
existing terminal payoff primitive supplies the synthetic close value. The
journal records exact Decimal cash, fees, position, and realized P&L in the
same SQLite file as runtime safety state. It reopens the journal and runtime
store, latches Emergency Stop, verifies Start and new paper exposure are
blocked, then reopens state to verify the latch.

The expected fixture arithmetic is final cash USDC 1,009.80 and net fixture
P&L USDC 9.80. These values are not market prices, fills, alpha, executable
EV, or authority to trade. The database is retained at the specified path for
inspection and should be handled as test evidence.
