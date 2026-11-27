# Offline Paper Bot

This is a terminal-operated engineering demonstration. It replays one fixed
synthetic long-call quote fixture through the existing paper guard and
append-only journal. It does not read market data, connect to an exchange,
submit orders, use credentials, or establish strategy performance.

## Start on Windows

From the repository root in PowerShell:

```powershell
.\run-paper.bat favorable
```

Terminal mode requires an initial cash amount of exactly `100.00` USDC. Its
optional second argument is rejected unless its numeric value equals `100.00`,
before a runtime data directory is created. This does not approve or infer a
risk budget:

```powershell
.\run-paper.bat favorable 100.00
```

The launcher keeps the process in the foreground. It uses the repository
virtual environment when present, otherwise Python 3.12 from the Windows
Python launcher. Terminal mode creates no HTTP server and needs no browser. It
stores safety state and one SQLite journal per run below
`%LOCALAPPDATA%\OV1\OfflinePaperBot`.

Select one of the three fixed fixture scenarios before launch:

```powershell
.\run-paper.bat favorable
.\run-paper.bat adverse
.\run-paper.bat no-opportunity
```

The terminal emits JSON Lines for each persisted decision and journal event,
followed by account snapshots and a final summary. Records include existing
session, quote, command, fill, sequence, and hash identities; synthetic
provenance; action and reason code; any actual capital/safety rejection; cash,
position, fees, realized P&L, and runtime/replay state. A fixture-policy
`NO_TRADE` reason is not mislabeled as a PaperGuard rejection. Open-position
equity is `UNKNOWN` because no validated liquidation mark is available.
Each decision is a hash-linked `PAPER_DECISION` event in the authoritative
PaperJournal. BUY/CLOSE decisions and their fills commit atomically; the runtime
event database receives a secondary telemetry copy only.

Favorable and adverse scenarios produce a synthetic BUY, HOLD, and CLOSE when
their fixed 5.10 USDC entry debit is affordable; no-opportunity produces two
NO_TRADE decisions. An unaffordable entry records
`NO_TRADE / INSUFFICIENT_PAPER_CASH_FOR_ENTRY` without a fill or fee. A
completed replay stops automatically. Ctrl+C safely stops paper decisions,
preserves any open position without force-closing it, prints the final
persisted state, and exits with status 130.

## Interrupted terminal run recovery

Run the same command again with the same `--data-dir`, scenario, and
`100.00` USDC amount to resume one unfinished, verified synthetic fixture run.
The app reconstructs its quote cursor from hash-verified `PAPER_DECISION`
events and verifies the matching fills, source fingerprint, cash, fees,
position, and realized P&L before it starts. `START` reports `RESUMED`, the
same run/session identifiers, and the restored quote cursor. Previously
persisted decisions may be printed again in the new process, but each journal
event is emitted once per process and carries its original event hash and
sequence.

Recovery fails closed with `RECOVERY_BLOCKED / NO_TRADE` if journal integrity,
source identity, run identity, decision cursor, accounting, or persisted safety
state cannot be verified; if more than one unfinished run exists; if the
requested fixture or starting cash differs; or if Emergency Stop is latched
while a position remains open. In that state the launcher does not create a
new `$100` run. Preserve the data directory for diagnosis. Do not move or edit
its SQLite files, change the fixture or bankroll to get around the block, or
reset the Emergency Stop latch. Recovery continues only the fixed synthetic
fixture; it is not a real-market resume facility.

The browser Control Center remains available as an optional legacy mode by
omitting `--terminal` from the existing CLI command:

```powershell
py -3.12 -m ov1.cli paper-app --scenario favorable --initial-cash-usdc 100.00 `
  --data-dir "$env:LOCALAPPDATA\OV1\OfflinePaperBot" --port 8766 --pace-seconds 2
```

That mode binds only to `127.0.0.1:8766` and requires a browser. The normal
`run-paper.bat` command does not start it.

The dashboard reports four independent facts: `SERVER_ONLINE` means the local
status API answered; `PAPER_RUNNING` / `PAPER_PAUSED` / `PAPER_STOPPED` is the
paper runtime; `REPLAY_ACTIVE` / `REPLAY_PAUSED` / `REPLAY_STOPPED` /
`REPLAY_COMPLETED` describes fixture progress; and
`EMERGENCY_STOP_LATCHED` reports the persistent safety latch. Status polling
only reads local state. It does not place trades or contact an exchange. If a
status request fails, the UI reports server-status unavailability separately
and does not rewrite the last paper state as an API error.

## Browser-mode controls and shutdown

- **Start** starts or resumes the current unfinished fixture run.
- **Pause / Resume** freezes and continues fixture progression.
- **Stop** stops paper decisions while preserving the journal and any open
  position. The HTTP server stays online so the dashboard remains readable.
- **Restart** starts a new, uniquely named fixture journal without replaying
  fills into the previous run.
- **Emergency Stop** latches the safety database, stops paper replay, and
  blocks new exposure and all future starts/restarts. It does not liquidate an
  open fixture position or stop the HTTP server. The latch has no UI reset path.
- Stop the application with **Ctrl+C in the launcher terminal**. Wait for the
  `received Ctrl+C; stopping safely` message. If Windows then asks
  `Terminate batch job (Y/N)?`, enter `Y` to close the stopped foreground
  launcher. Do not force-kill the Python process; verify the loopback port is
  released before starting another instance. Application shutdown is separate
  from both paper Stop and Emergency Stop; the journal and safety latch remain
  persisted after the server exits.

The dashboard marks the mode `OFFLINE_PAPER`, authority `NO_TRADE`, and all
prices/decisions as `SYNTHETIC_FIXTURE`. The paper journal endpoint is
read-only. The local API accepts only same-origin loopback control requests.

The Control Room shows starting cash from the persisted journal alongside
cash, P&L, fees, and position. The canonical capital tier is displayed as
`UNKNOWN` for USDC because tier thresholds are USD-denominated and no
USDC/USD conversion is configured. No risk budget or T04 classification is
inferred from the 100 USDC balance.

Expected final ledger values after each scenario completes:

| Scenario | Cash (USDC) | Realized fixture P&L | Fees | Position |
|---|---:|---:|---:|---:|
| FAVORABLE | 100.80 | +0.80 | 0.20 | 0 |
| ADVERSE | 98.55 | -1.45 | 0.20 | 0 |
| NO_OPPORTUNITY | 100.00 | 0.00 | 0.00 | 0 |

The pre-existing paper-loop and round-trip demonstration fixtures retain an
explicit legacy `1000.00` USDC balance. These values are fixture arithmetic,
not market prices, venue fills, alpha, executable EV, or permission to trade.

These are fixed fixture arithmetic, not market prices, venue fills, alpha,
executable EV, or permission to trade. The offline paper application does not
change Frozen S2 or the Research Stop Gate.
