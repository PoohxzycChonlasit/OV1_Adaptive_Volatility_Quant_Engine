# Fresh installed offline paper run — operator guide

This guide reproduces the bounded synthetic FAVORABLE run used for `OV1_FRESH_OFFLINE_PAPER_OPERATOR_E2E_001`. It is an engineering fixture only, not market data, a trading recommendation, or evidence of strategy performance.

## Launch (Windows PowerShell)

```powershell
$install = 'C:\Users\POOHXYZ\AppData\Local\Temp\ov1-installed-control-room-acceptance-20261022-1792643979814-411086730'
$env:PYTHONPATH = 'F:\quant\OV1_Adaptive_Volatility_Quant_Engine\.venv\Lib\site-packages'
$runRoot = Join-Path $env:TEMP ('ov1-paper-favorable-' + [guid]::NewGuid().ToString('N'))
$stateDir = Join-Path $runRoot 'runtime-state'
& (Join-Path $install 'venv\Scripts\ov1.exe') paper-app `
  --scenario favorable `
  --data-dir $stateDir `
  --port 0 `
  --pace-seconds 2 `
  --evidence-root 'F:\quant\OV1_Adaptive_Volatility_Quant_Engine\evidence\OV1-001'
```

The launcher prints a loopback URL such as `http://127.0.0.1:<assigned-port>/`. Open that address for the existing runtime controls, or append `/control-room` for the read-only Control Room. `--port 0` asks Windows to assign an available local port. Keep this PowerShell window open.

Use `Start`, `Pause`, and `Resume` to observe the finite three-quote replay. The replay completes and transitions to `PAPER_STOPPED`; the read-only Control Room shows the run ID, progress, fixture decisions and ledger. `NO_TRADE` describes the authority boundary, not a claim that this favorable fixture made no paper fills.

## Shutdown

Press **Ctrl+C in the same PowerShell window**. Wait for `Offline paper application received Ctrl+C; stopping safely.` The local server then exits. The current mission’s test session was started through a hidden runner and was stopped using its documented loopback-only `POST /api/shutdown` route after the replay completed.

## Known limits

- The CLI exposes only `favorable`, `adverse`, and `no-opportunity` scenarios; it has no bankroll option. The installed fixture starts with `1000.00 USDC`. That is synthetic test capital and is not the $100 research ceiling.
- The isolated wheel environment did not contain the declared `pydantic` runtime dependency. For this verification, `PYTHONPATH` reused the already-local project `.venv`; no dependency was downloaded. The installed package and HTML were loaded from the temporary wheel installation. Remove the `PYTHONPATH` workaround only in an environment where the package dependencies are already installed normally.
- Synthetic decisions, fills, and P&L do not establish market source admission, alpha, executable fills, or net EV.
