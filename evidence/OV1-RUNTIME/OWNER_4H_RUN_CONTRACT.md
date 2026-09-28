# Owner 4-hour no-order runtime run contract

**Status:** `OV1_RUNTIME_VERTICAL_SLICE_READY_FOR_OWNER_4H_TEST`. Prepared only; no 4-hour run has started or been validated.

## Purpose and mode

Observe the local no-order runtime for four hours on public Deribit Test BTC/USDC index data. The runtime’s safety gate reports `NO_TRADE`; it does not run Q/P strategy logic, create orders, or validate executable economics. OV1-000E remains research-only and awaits its independent audit.

## Startup

- From the repository root, run `.\run.bat` once in a console.
- Expected local page and API: `http://127.0.0.1:8765/`.
- The default database is `data/evidence/runtime/runtime.sqlite3`. The runtime reads only non-secret process settings; it does not load `.env` or read credential variables.
- Keep the console open. Start the four-hour timer only after the page reports `RUNNING`, `DERIBIT_PUBLIC_TEST_HTTP · FRESH`, a recent heartbeat, and `NO_ORDER`.
- Run duration: 4 hours from that healthy start.

## Monitoring bounds

- **Mode:** `NO_ORDER` (paper trading and order simulation are not implemented).
- **Heartbeat:** latest heartbeat age at most 30 seconds.
- **Market-data freshness:** local receive age at most 60 seconds; public HTTP poll interval 10 seconds and request timeout 5 seconds.
- **Gaps:** record the displayed gap count. With the 10-second public poll, a gap is counted when valid samples are more than 30 seconds apart.
- **Reconnects:** `NOT_APPLICABLE_HTTP_POLLING_HAS_NO_PERSISTENT_CONNECTION`. Each public read is stateless; the next poll is the retry.
- **Errors:** abort after 3 consecutive public poll errors, if state remains `DEGRADED` for over 120 seconds, or immediately on a persistence failure, live-state violation, unexpected API exposure, or inability to stop cleanly.
- **Restarts:** maximum 2 owner-initiated runtime/process restarts during the four-hour window. Record the persisted restart count and the reason for every restart.
- **Resource metrics:** record process working set, CPU, thread count, and host memory at start, hourly, and end. Abort if the process exceeds 1 GiB working set or sustains more than 50% of one CPU core for 5 minutes, or if resource pressure interrupts the heartbeat.
- **Account fields:** positions, orders, fills, balance, and PnL are unavailable in no-order mode and must not be inferred from zero values.

## Controls

- **Stop runtime:** press the Web Control Center’s Stop button. This leaves the local API available in `STOPPED`.
- **Close the process cleanly:** press Ctrl+C in its console, or send a same-origin local POST to `http://127.0.0.1:8765/api/shutdown`.
- **Emergency stop:** use the Web Control Center’s Emergency stop button. It latches across process restarts and blocks future starts. There is no runtime/API clear operation.

## Evidence path and record

Keep the application’s SQLite database at `data/evidence/runtime/runtime.sqlite3`. Save the owner’s final run receipt and any exported status/error snapshots under `data/evidence/runtime/owner-4h/<run-id>/`. Record the exact start/end UTC, hourly heartbeat/data ages, sample/gap/poll-error/restart counts, warnings, and resource measurements. Preserve any aborted run receipt.

## Success criteria

- Four continuous hours completed with no orders, private API access, or live authority.
- Runtime remained `RUNNING` with public test data fresh within 60 seconds and heartbeat within 30 seconds, except for any documented owner pause.
- Last decision remained `NO_TRADE` with the research-only reason visible; no executable edge, fill, PnL, or account state was inferred.
- No more than 2 owner-initiated restarts; no 3-error abort threshold, prolonged `DEGRADED` state, or unresolved warning.
- Final stop and process shutdown completed cleanly; SQLite state, error history, and owner receipt are preserved.

## Abort criteria

Abort and stop the runtime if any monitoring bound is exceeded, state is unknown, the local control API stops responding, persistent storage fails, the public source is misidentified, any order/private/live capability appears, or the emergency stop is invoked. Record the exact UTC, last status, recent warnings/errors, and resource values. Do not restart after an emergency-stop latch during this run.

**Owner action required:** launch and supervise this contract manually. Codex has not launched, scheduled, or claimed this four-hour run.
